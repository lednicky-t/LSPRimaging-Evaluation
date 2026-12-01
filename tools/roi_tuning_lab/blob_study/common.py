# ruff: noqa  (lab script: dense one-line style, scripts share names through exec / star imports; a record of a study, not app code)
"""Shared headless setup for the blob-vs-objective study on the real LbL session (read-only: autosave suspended by build_modules)."""
import sys
from pathlib import Path
sys.path.insert(0, r"c:\Users\Admin\Documents\GitHub\LSPR-Suite\apps\LSPRi\eva\tools")
import analysis_stage_timing as st
import numpy as np
_ = np  # re-exported: the study scripts get np from here through 'from common import *'
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])

Z = Path(r"C:\Users\Admin\Desktop\Data_PyTest\LbL\05_LbL_pumpplan_Ch1_PAH_Ch2_PSS_Ch3_4_buffer_20ulpermin_60cycles_v2_LED_V2_1279x879_2655x27_c80IZ_u16.ome.zarr")
S = Z / "sessions" / "2026-11-20_174644"
OUT = Path(r"C:\Users\Admin\AppData\Local\Temp\claude\d20bd1fc2c737d78\3d7ecdee-0e70-4b8c-b094-9d8bca17c68e\scratchpad")
BASE = (67, 123)
SIGNAL = (159, 175)


def load():
    ds = st.load_one(Z)
    m, _state = st.build_modules(ds, S)
    return ds, m, m._modules
