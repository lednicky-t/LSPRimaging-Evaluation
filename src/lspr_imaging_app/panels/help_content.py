"""The words of the app's own help: the "?" text of each panel and the "Getting started" walk-through. Plain text, no widgets.

**This is the one file to edit when a sentence of the help is wrong or a feature changes.** Nothing here computes anything. The text is
HTML only for bold and lists (`<b>`, `<ul>`, `<li>`, `<p>`); write `&gt;` for ">" and `&amp;` for "&".

**Keys come from the shortcut table.** Write ``[[file.open_dataset]]`` where the key belongs: it is replaced by what `shortcuts.display` gives
for that id ("Ctrl+O"), so the help cannot name a key the app does not use. An id that does not exist stays visible as ``[[id]]`` in the text
and is logged as a warning (a help page that fails to open would be worse); `tests/unit/test_lspri_help_content.py` fails on it.

Who shows it: `PanelContainer(help_text=...)` (the "?" button in a panel's header, `app_wiring/dock_layout.build_dock_layout`) and
`getting_started_dialog.GettingStartedDialog` (Help > Getting started).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from ..shortcuts import display

logger = logging.getLogger(__name__)

_KEY = re.compile(r"\[\[([A-Za-z0-9_.]+)\]\]")


def resolve_keys(text: str) -> str:
    """Replace every ``[[id]]`` by the keys (or mouse gesture) of that shortcut-table row."""

    def one(match: re.Match[str]) -> str:
        try:
            return display(match.group(1))
        except KeyError:
            logger.warning("help text names the unknown shortcut id %r", match.group(1))
            return match.group(0)

    return _KEY.sub(one, text)


def key_ids(text: str) -> list[str]:
    """The shortcut ids a text names (for the test)."""
    return _KEY.findall(text)


@dataclass(frozen=True)
class HelpStep:
    title: str  # the entry in the list: "1. Open a dataset"
    where: str  # one line: where to find it
    body: str  # HTML


# -- the "?" button of each panel (keyed by the dock title) -------------------------------------------------------------------------

_MORE = "<p>The whole path from opening a dataset to a result: <b>Help &gt; Getting started</b>.</p>"

PANEL_HELP: dict[str, str] = {
    "Image": (
        "<p><b>Image</b>: the dataset's picture at one wavelength and one cube, with the ROIs on top. Everything you do to the picture and to the "
        "ROIs starts here.</p>"
        "<ul>"
        "<li><b>Sliders</b>: Wavelength (nm) and Cube (one cube = one complete wavelength scan = one point in time). Click, drag, or turn the "
        "mouse wheel over a slider. Play runs through them like a slideshow.</li>"
        "<li><b>Tabs across the top</b>: Image tools (rotate, flip, crop, pixel size), Mask (pixels to ignore), ROIs (select, link, group, arrays), "
        "Corrections (the shift of the picture between wavelengths, and the position check over time), Background (uneven lamp light), Analysis (the Scan), "
        "OME-Zarr (export of the pictures). "
        "The (i) icon explains the open tab.</li>"
        "<li><b>Beside the image</b>: the selection tools (rectangle, lasso, wand, brush, select by value) and the view ribbon (layers, colours). "
        "Right-click a button for its settings.</li>"
        "<li><b>On the image</b>: the wheel zooms, a middle-button drag pans, a click selects the ROI under the pointer, a right-click opens the menu "
        "of what can be done there.</li>"
        "</ul>" + _MORE
    ),
    "Histogram": (
        "<p><b>Histogram</b>: how many pixels have each brightness value in the picture shown on the Image panel.</p>"
        "<ul>"
        "<li>The shaded <b>highlight range</b> can be dragged, or typed into the two fields under it. The pixels inside it are marked on the image "
        "(show or hide the marking from the Image panel's view ribbon).</li>"
        "<li>The <b>Histogram range</b> tool beside the image turns the highlighted range into a selection; the Mask tab can then ignore those "
        "pixels.</li>"
        "<li>A right-click on the plot has its own menu (zoom, export of the plot); the settings button sets bins and the look of the curve.</li>"
        "</ul>"
        "<p>Use it to judge the exposure (is anything saturated?) and to choose which pixels to mask.</p>" + _MORE
    ),
    "ROI / Groups": (
        "<p><b>ROI / Groups</b>: the table of all ROIs (regions of interest), under collapsible group headers. It is the same selection as on the "
        "image: select rows here and the ROIs are selected there, and the other way round.</p>"
        "<ul>"
        "<li>Right-click the column headers to choose the view: a simple one, the geometry (x, y, size, rim), or the step columns with the "
        "numbers of each experiment step (they need a Scan).</li>"
        "<li>Edit a cell with a double-click or F2, or turn the wheel over a number. With several ROIs selected the edit goes to all of them "
        "(one undo step).</li>"
        "<li>Copy cells: [[roi_table.copy]]. Paste: [[roi_table.paste]]. Fill the top row's value down the selection: [[roi_table.fill_down]]. "
        "Move ROIs in the list (they are renumbered): [[roi_table.move]].</li>"
        "<li>Right-click a row or a group header for the commands that apply right now (group, colour, delete ...).</li>"
        "<li>The chart button plots the selected columns (click their headers) over the ROIs or groups, as points / lines or a histogram; a click on a point or bar "
        "selects its ROIs. Type, rows and colour are in its Plot menu, a histogram's bins in the plot's Axes menu.</li>"
        "</ul>" + _MORE
    ),
    "Spectra": (
        "<p><b>Spectra</b>: the spectrum of each selected ROI, at the cube shown on the Image panel. Select ROIs in the table or on the image and "
        "this follows. It never starts an analysis: it draws what the last <b>Scan</b> stored.</p>"
        "<ul>"
        "<li><b>Formula</b>: how the stored sample and reference values become one number per wavelength (absorbance by default).</li>"
        "<li><b>Fit</b>: a curve through each spectrum (polynomial, Gaussian, or the shift against the ROI's reference spectrum), limited to the "
        "<b>fit window</b> if you set one.</li>"
        "<li><b>Metric</b>: the number read off the fit (maximum or centroid), marked with a diamond. This is what the Sensorgram plots over "
        "time.</li>"
        "<li>The dashed line is the wavelength shown on the Image panel; drag its circle on the x axis to change that wavelength.</li>"
        "<li><b>Dimmed curves</b> mean the ROIs, masks or settings changed since the Scan. Scan again (Image panel, Analysis tab): nothing is "
        "recalculated behind your back.</li>"
        "</ul>" + _MORE
    ),
    "Sensorgram": (
        "<p><b>Sensorgram</b>: the metric of the selected ROIs against time. A peak that shifts is the measurement. The x axis is time (s) or the "
        "cube number. The dashed line is the current cube; click the plot to move the cube slider there.</p>"
        "<ul>"
        "<li><b>Data</b> tab: one line per ROI, or an average of all ROIs or by group (each ROI is fitted alone first and the finished traces are "
        "combined, never the spectra); smoothing, spike removal, baseline, export.</li>"
        "<li><b>View</b> tab: how everything is drawn.</li>"
        "<li><b>Experimental plan</b> tab: the steps of the experiment shown as a bar; edit them, evaluate steps (for example the shift S &minus; B) "
        "and run the checks. Import the plan with File &gt; Import &gt; Experiment Plan / Metadata.</li>"
        "</ul>" + _MORE
    ),
}


def help_for(panel_title: str) -> str | None:
    """The "?" text of the dock called ``panel_title`` with its keys filled in; ``None`` for a dock with no help."""
    text = PANEL_HELP.get(panel_title)
    return None if text is None else resolve_keys(text)


# -- Help > Getting started ---------------------------------------------------------------------------------------------------------

GETTING_STARTED: tuple[HelpStep, ...] = (
    HelpStep(
        "1. Open a dataset",
        "File &gt; Open Dataset... ([[file.open_dataset]])",
        "<p>Pick the folder of a dataset. <b>OME-Zarr is the format to use</b>: it is much faster, and it is stored in chunks, so the app reads "
        "only the pixels it needs. A TIFF stack (files named like <i>WL500Frame0.tif</i>: wavelength and cube) opens too, and so does a folder of "
        "raw camera frames (<i>RawImage_1.raw</i>, ...) with its <i>EvaluationResults.csv</i>, which gives the wavelengths and times; step 3 "
        "turns either into OME-Zarr.</p>"
        "<p>It loads in the background and the status bar says when it is done. The Image panel then shows the first picture.</p>"
        "<p><b>File &gt; Dataset Manager</b> ([[file.dataset_manager]]) shows what was loaded (folder, counts, size), the experiment plan, and "
        "your sessions.</p>"
        "<p>Your work (ROIs, masks, settings, the scan) belongs to a <b>session</b> of the dataset. <b>File &gt; Session &gt; New Session</b> "
        "starts a blank one over the same images. The original image files are never changed.</p>"
        "<p>To get back to earlier work, <b>File &gt; Session &gt; Recent Sessions</b> lists the last ten sessions opened, of any dataset, and "
        "<b>Find Sessions...</b> looks through a folder and its subfolders and shows what each session holds before you open it.</p>"
        "<p>To reuse ROIs, the rotation and crop, the mask or settings of another session (of this dataset or another one), use "
        "<b>File &gt; Import &gt; Session Parts...</b>: tick what to bring, into this session or a new one. <b>Preview</b> puts it in place "
        "so you can look at it everywhere; nothing is saved until you press <b>Keep</b> on the status bar (<b>Revert</b> puts everything "
        "back). Undo takes a kept import back, and the session as it was is kept beside it as a backup file.</p>",
    ),
    HelpStep(
        "2. Check the data",
        "Image panel ([[panels.image]]): the sliders and the frame tools above them; File &gt; Import",
        "<p>Look through the data before you work on it. A dataset is a stack of pictures: one per <b>wavelength</b>, repeated for every "
        "<b>cube</b> (one complete wavelength scan = one point in time). Is there signal? Is it in focus? Is anything saturated or dusty? "
        "Did something go wrong in one cube?</p>"
        "<ul>"
        "<li>The <b>Wavelength</b> and <b>Cube</b> sliders pick the picture: click, drag, or turn the mouse wheel over a slider. "
        "<b>Play</b> steps through them like a slideshow. On the image the wheel zooms and a middle-button drag pans.</li>"
        "<li><b>Reference wavelength</b>: choose the wavelength with the best contrast. Auto rotate, the ROI finder and the chromatic "
        "correction work on it, and the best results come from the best picture. The frame tools (the icon row above the sliders; also in a "
        "slider's right-click menu): <i>Find reference</i> scores every wavelength of the cube on screen by how much darker the spots are than the background (much darker pixels, such as an unlit strip, are not counted as spots) and keeps the best; "
        "<i>Set reference</i> uses the one on screen; <i>Go to reference</i> jumps there.</li>"
        "<li><b>Dark frame</b>, if the dataset has one (a frame taken with the light off, 0 nm): a 0 nm frame is taken as the dark background "
        "automatically; the same row lets you pick another wavelength or clear it.</li>"
        "<li><b>Frames to ignore</b>: mark a whole cube, or one wavelength in every cube, as ignored. It is left out of fits and analysis; "
        "the data is kept, and the mark can be taken back.</li>"
        "<li><b>Load the metadata</b> (<b>File &gt; Import &gt; Experiment Plan / Metadata...</b>): the measuring times, the pump plan and "
        "the notes. It matches every frame to its time in the experiment, which the time axis of the Sensorgram and the plan bar need. "
        "Several files can be picked at once.</li>"
        "</ul>",
    ),
    HelpStep(
        "3. Prepare the pictures and export to OME-Zarr",
        "Image panel &gt; the Image tools tab, then the OME-Zarr tab",
        "<p>Do the picture operations <b>first</b>, because the export writes the pictures as they look after them. The open tab's (i) icon "
        "explains its buttons.</p>"
        "<ul>"
        "<li><b>Image tools</b>: <i>rotate</i> (click two points that should be level, or Auto rotate, which finds the array of spots and "
        "levels its rows), <i>crop</i> (drag a box around the part you need), <i>flip</i>.</li>"
        "<li><b>Size calibration</b> (click two points a known distance apart): optional, but advised.</li>"
        "<li><b>OME-Zarr</b> tab (also File &gt; Export &gt; Dataset as OME-Zarr...): writes the pictures as an OME-Zarr dataset, rotated, flipped and cropped as shown. Not required, but advised: "
        "OME-Zarr loads and calculates much faster than a TIFF stack, and because the rotation is already in the exported pixels, nothing has "
        "to be rotated again during the calculations. The tab's (i) icon explains chunks and shards.</li>"
        "<li>The session icon of the OME-Zarr tab takes ROIs, masks and corrections you already made along into the exported dataset.</li>"
        "</ul>",
    ),
    HelpStep(
        "4. Load the OME-Zarr and mask",
        "File &gt; Open Dataset... ([[file.open_dataset]]); Image panel &gt; the selection tools and the Mask tab; Histogram panel ([[panels.histogram]])",
        "<p>Open the exported OME-Zarr folder. Then mask the pixels that must not count: dust, saturated pixels, anything that is not substrate or "
        "sample. Masked pixels are kept out of the ROI sampling and the background estimate. There are several ways:</p>"
        "<ul>"
        "<li><b>Draw a selection</b> with the tools beside the image (rectangle, lasso, magic wand, brush) and use the <b>Mask</b> tab to add it "
        "to the mask, subtract it, replace the mask by it, or make the mask the selection.</li>"
        "<li><b>Select by value</b> (also beside the image): <i>Histogram range</i> picks the pixels in the range highlighted on the Histogram, "
        "<i>Threshold</i> and <i>Local contrast</i> pick pixels that stand out from their surroundings.</li>"
        "<li><b>Feature map</b> (Mask tab): finds the small features of the picture and selects them, ready to add to the mask.</li>"
        "<li><b>Scan / Auto mask</b> (Mask tab): marks and masks the frames where something crossed the field.</li>"
        "<li>A mask can be saved to and loaded from a PNG.</li>"
        "</ul>"
        "<p>The <b>Histogram</b> panel counts how many pixels have each brightness in the picture on screen. Drag its highlighted range (or type "
        "the two numbers): the pixels inside it are marked on the image. It tells you whether anything is saturated, and the Histogram range "
        "tool turns the range into a selection. Every panel has a <b>?</b> in its header with the same kind of short explanation.</p>",
    ),
    HelpStep(
        "5. Find the ROIs",
        "Image panel &gt; the ROIs tab, right-click on the image; the ROI / Groups panel ([[panels.roi_groups]])",
        "<p>An <b>ROI</b> (region of interest) is one spot you measure.</p>"
        "<ul>"
        "<li><b>Sample and reference.</b> A <b>sample</b> ROI is the spot itself; its <b>reference</b> is the surrounding substrate. For each "
        "ROI alone, the signal is the sample compared with its reference, wavelength by wavelength. A sample can have a <b>rim</b>, a ring "
        "around it (set by its offset from the edge and its thickness) that serves as its reference; or you can <b>link</b> it to "
        "reference ROIs of their own ([[links.link]]; unlink [[links.unlink]]). A rim can be turned into a linked reference ROI from the "
        "right-click menu.</li>"
        "<li><b>Geometry.</b> A ROI is a <b>circle</b> (diameter), a <b>rectangle</b> (width, height, angle), or a <b>pixel map</b> (the pixels "
        "of a selection, any shape). Right-click the image on the ROIs tab and choose <b>Add ROI</b>: circle, rectangle, or from the "
        "current selection. The <b>Array</b> and <b>Find</b> tools place a whole grid of spots at once.</li>"
        "<li><b>Select and move.</b> Click a ROI to select it (Ctrl or Shift adds). Drag a rectangle on the ROIs tab to select several. Drag "
        "with the right button to move the selected ROIs.</li>"
        "<li><b>Stripes</b> (beside Array and Find): for a striped sample: finds the stripes in the image and puts a sample ROI on each and reference ROIs on the gaps between them.</li>"
        "<li><b>Ignore.</b> Right-click a ROI and choose <b>Ignore ROI</b>: it stays drawn (grey) but is left out of every number and plot. "
        "<b>Stop ignoring ROI</b> takes it back.</li>"
        "<li><b>Groups.</b> Group ROIs that belong together, for example one array or one condition ([[groups.group]]; ungroup "
        "[[groups.ungroup]]). A group has a name and a colour, and the Sensorgram can average by group.</li>"
        "<li><b>The ROI / Groups table</b> lists every ROI under its group. Selecting rows selects the ROIs on the image, and the other way "
        "round. Type a position, size or rim, or turn the wheel over a number; with several ROIs selected the edit goes to all of them. Copy "
        "and paste cells, fill a value down, reorder, sort, and right-click the headers to choose the columns.</li>"
        "<li>Everything is undoable: [[edit.undo]].</li>"
        "</ul>",
    ),
    HelpStep(
        "6. Chromatic correction",
        "Image panel &gt; the Corrections tab",
        "<p><b>Strongly advised</b> whenever the pictures need it. The optics shift the picture a little from one wavelength to the next, so "
        "one ROI would sit on slightly different pixels at different wavelengths, and that bends its spectrum. Flip through the wavelengths: "
        "if a spot moves, correct it.</p>"
        "<ul>"
        "<li><b>Run</b> finds landmarks (spots) on the reference picture and follows them through all the wavelengths. From how they move "
        "it fits a correction for every wavelength (an affine or a similarity / radial model), which puts each wavelength's picture back onto "
        "the reference one.</li>"
        "<li>The <b>wand</b> switches the correction on and off; the tab turns green while it is applied. The eye shows the landmarks; the "
        "gear sets how many, and how far they may move; the bin clears the landmarks and the correction.</li>"
        "<li>It works on the reference wavelength, so choose that first (step 2).</li>"
        "<li>The <b>Position</b> button of the same tab measures where each frame sits against the reference cube (a click: quick check, "
        "right-click: the full check and its results). It only measures.</li>"
        "<li>Tick <b>Check stability across dataset</b> in the gear to ask whether that one correction fits the whole run: Run then also "
        "repeats the search on cubes at 0, 25, 50, 75 and 100 % of the run and tells you which cube differs most from the reference cube, in "
        "pixels. It also shows the difference inside the area the landmarks cover (outside it the fits extrapolate) and which cube is most "
        "unlike the others when they are compared with each other. It takes about five times as long and changes nothing.</li>"
        "</ul>",
    ),
    HelpStep(
        "7. Background (usually not needed)",
        "Image panel &gt; the Background tab",
        "<p>The lamp does not light the field evenly. Background removal divides each picture by a smooth estimate of the lighting, left out "
        "where ROIs and masks are.</p>"
        "<p><b>It only makes a difference for ROIs without a rim, or ROIs that are not symmetric</b> (the sample and its reference then see "
        "different lighting). For a sample with a symmetric rim the lighting cancels when the sample is compared with its reference, so "
        "background removal changes nothing there and only adds calculation time. If your ROIs have rims, leave it off.</p>"
        "<p>The tab is green while it is applied.</p>",
    ),
    HelpStep(
        "8. Scan",
        "Image panel &gt; the Analysis tab &gt; the Update button",
        "<p><b>Nothing is calculated until you press Update.</b> Update reads the pictures of the cubes that are out of date (on a new session: "
        "every cube) and stores, for each ROI, the mean of its sample and reference pixels (with their spread and pixel counts) in the session. "
        "The Spectra and Sensorgram panels only draw those stored numbers.</p>"
        "<ul>"
        "<li>The button is <b>amber</b> while something is out of date and dim (<b>Up to date</b>) when every stored number is current.</li>"
        "<li>While a scan runs the button is <b>Stop</b>; the cubes that finished stay saved.</li>"
        "<li>Right-click it for <b>Complete scan</b>: every cube again, whatever is stored.</li>"
        "<li>With ROIs selected, only those are scanned (plus linked reference ROIs and neighbours your edit affected).</li>"
        "<li>After you change ROIs, masks, background or chromatic correction, the old results are shown <b>dimmed</b>: they are out of date. "
        "Press Update.</li>"
        "</ul>",
    ),
    HelpStep(
        "9. Read the spectra",
        "Spectra panel ([[panels.spectra]])",
        "<p>Select ROIs (in the table or on the image). The Spectra panel draws, for the cube shown on the Image panel, one spectrum per ROI "
        "(absorbance by default).</p>"
        "<ul>"
        "<li><b>Fit</b> and <b>fit window</b> choose the curve through the points.</li>"
        "<li>The <b>metric</b> (maximum or centroid of the fit, marked with a diamond) is the one number per spectrum that the Sensorgram uses.</li>"
        "<li>Change the wavelength on the Image panel and the dashed line follows; the spectra themselves belong to the cube, not the wavelength.</li>"
        "</ul>",
    ),
    HelpStep(
        "10. Follow the shift in time",
        "Sensorgram panel ([[panels.sensorgram]])",
        "<p>The metric of each selected ROI at every cube, against time. A peak that shifts is the measurement.</p>"
        "<ul>"
        "<li><b>Data</b> tab: one line per ROI or averages; smoothing, spike removal, baseline.</li>"
        "<li><b>Experimental plan</b> tab: the solutions and flow steps as a bar under the curves (from the metadata of step 2). Refractive "
        "indices come with <b>File &gt; Import &gt; Refractive Indices</b>.</li>"
        "<li>Click the plot to move the Cube slider there.</li>"
        "</ul>",
    ),
    HelpStep(
        "11. Save and export",
        "Each plot's export button; the File menu",
        "<ul>"
        "<li>The export button of a plot: <b>Save figure</b>, <b>Copy figure</b>, <b>Save data</b>.</li>"
        "<li><b>File &gt; Export</b>: the acquisition metadata (JSON) and the dataset as OME-Zarr (step 3).</li>"
        "</ul>",
    ),
    HelpStep(
        "12. Finding your way around",
        "View menu; the ? and (i) icons; Help menu",
        "<ul>"
        "<li><b>Panels</b> show and hide from the View menu or by key: Image [[panels.image]], Histogram [[panels.histogram]], "
        "ROI / Groups [[panels.roi_groups]], Spectra [[panels.spectra]], Sensorgram [[panels.sensorgram]]. "
        "<b>View &gt; Panel Presets</b> arranges them for a task (Image Tools [[presets.image_tools]], ROI [[presets.roi]], Analysis "
        "[[presets.analysis]], Visualization [[presets.visualization]]).</li>"
        "<li>Every panel has a <b>?</b> in its header that says what it is for. The Image panel's tabs each have an <b>(i)</b> icon.</li>"
        "<li>Rest the pointer on a button for its tip. A greyed button, when clicked, says what is missing.</li>"
        "<li>Right-click almost anywhere: the menu offers only what can be done at that moment.</li>"
        "<li>All keys and mouse gestures: <b>Help &gt; Keyboard shortcuts</b> ([[help.shortcuts]]). Preferences: [[edit.preferences]]. "
        "Messages and errors of the app: <b>Help &gt; Log Console</b> ([[help.log_console]]).</li>"
        "</ul>",
    ),
)


def step_html(step: HelpStep) -> str:
    """One page of Getting started as HTML: the title, where to find it, then the text."""
    return f"<h3>{step.title}</h3><p><b>Where:</b> {resolve_keys(step.where)}</p>{resolve_keys(step.body)}"
