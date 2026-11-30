# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
import sys, pickle
sys.path.insert(0, r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
from common import Lattice, OUT, load, make_request

def main():
    ds, m, inner = load()
    req = make_request(ds, inner, [17], Lattice(3, 2.0))
    print(req.statistics)
    print(req.metric)
    pickle.dump({"statistics": req.statistics, "metric": req.metric, "first": req.first_unix_ms, "last": req.last_unix_ms, "cubes": req.cubes}, open(OUT / "req.pkl", "wb"))
    # frame bookkeeping for the image analysis
    print("wavelengths of cube 70:", [wl for wl in inner.dataset.wavelengths_for_cube(70)][:30])
    print("geometry:", inner.geometry.settings())
    print("bg:", inner.background.settings().flatten_background_enabled, inner.background.settings().flatten_background_sigma_px, inner.background.settings().flatten_background_binning)

if __name__ == "__main__":
    main()
