from __future__ import annotations

# 2 (2026-10-26): the optional `plan` field - the experiment's steps (`lspr_core.ImagingPlan`: label, start / end on
# the measurement clock, the plan file's pump / valve settings). Additive: a version 1 file has no `plan` and loads
# unchanged (the plan is rebuilt from its comment events). A version 1 reader ignores `plan` (and would drop it if
# it saved the metadata again); this version refuses a file newer than itself instead of guessing.
ACQUISITION_METADATA_VERSION = 2
