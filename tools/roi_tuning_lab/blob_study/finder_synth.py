# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""Is Find* unbiased? Synthetic dark-disc arrays with known sub-pixel centres (pixel-index coordinates), run through the app's own finder."""
import sys
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import numpy as np
import analysis_stage_timing  # puts the app sources on sys.path
assert analysis_stage_timing
from lspr_imaging_app.roi.array_finder import FinderSeed, FinderSettings, find_candidates, build_array
from lspr_imaging_app.roi.array_detection import matched_filter, refine_nodes, prepare_contrast

rng = np.random.default_rng(3)


def render(h, w, centres, radius, edge=2.0, depth=0.3, noise=0.004, slope=(0.0, 0.0)):
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    img = 1.0 + slope[0] * (xx - w / 2) / w + slope[1] * (yy - h / 2) / h
    for cx, cy in centres:
        d = np.hypot(xx - cx, yy - cy)
        img = img * (1.0 - depth / (1.0 + np.exp((d - radius) / (edge / 4))))
    return (img + rng.normal(0, noise, img.shape)).astype(np.float32)


def run(label, **kw):
    h, w, pitch, radius = 520, 700, 80.0, 18.5
    cols, rows = 7, 5
    ox, oy = 70 + rng.uniform(-3, 3), 70 + rng.uniform(-3, 3)
    truth = np.array([(ox + c * pitch + rng.normal(0, 0.15), oy + r * pitch + rng.normal(0, 0.15)) for r in range(rows) for c in range(cols)])
    img = render(h, w, truth, radius, **kw)
    seed_true = truth[8]
    for seed_error in ((0.0, 0.0), (1.0, -1.0), (2.5, 2.0)):
        seed = FinderSeed(float(seed_true[0] + seed_error[0]), float(seed_true[1] + seed_error[1]), 2 * radius, None, None)
        s = FinderSettings()
        cand = find_candidates(img, (seed,), s)
        res = build_array(cand, s)
        err = []
        for p in res.member_xy:
            j = int(np.argmin(np.hypot(*(truth - p).T)))
            if np.hypot(*(truth[j] - p)) < 6:
                err.append(p - truth[j])
        err = np.array(err)
        # the app's own matched filter on the seed alone (what _refined does)
        contrast, _ = prepare_contrast(img, radius, smooth_sigma=0.7)
        centre, score = refine_nodes(matched_filter(contrast, radius), np.array([[seed.x, seed.y]]), radius, np.ones(img.shape, bool))
        mf = centre[0] - seed_true
        print(f"{label:34s} seed off by {seed_error}: Find* {len(err)}/{len(truth)} spots, error mean ({err[:, 0].mean():+.3f}, {err[:, 1].mean():+.3f}) px, sd ({err[:, 0].std():.3f}, {err[:, 1].std():.3f}); matched filter on the seed alone: ({mf[0]:+.3f}, {mf[1]:+.3f})")


run("flat background")
run("illumination gradient 10 %", slope=(0.10, 0.05))
run("soft edge 6 px", edge=6.0)
run("blur-like edge 10 px, depth 0.15", edge=10.0, depth=0.15)
